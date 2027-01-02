"""Offline A/B replay: python benchmarks/seen_titles.py ../base/pipeline/dedupe.py

Pass an unmodified dedupe.py from the same checkout revision. Both versions
read the current snapshot. Redirect pending and retry writes to temporary files.
Use --history-factor 10 --rounds 1 for one replay with ten times the history.
"""
import argparse
from contextlib import redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import common
import dedupe
import news_retry
import news_search


def replay(module, now, history_factor=1):
    original = module._is_unseen
    group = module._group
    load_seen = module._load_seen
    decisions = []
    seconds = 0.0
    group_seconds = 0.0

    def history(at):
        urls, titles = load_seen(at)
        if history_factor > 1:
            extra = [f"{title} {i}" for i in range(history_factor - 1) for title in titles]
            titles = extra + titles
        return urls, titles

    def timed(item, urls, titles):
        nonlocal seconds
        start = perf_counter()
        result = original(item, urls, titles)
        seconds += perf_counter() - start
        decisions.append(result)
        return result

    def timed_group(items):
        nonlocal group_seconds
        start = perf_counter()
        result = group(items)
        group_seconds += perf_counter() - start
        return result

    with TemporaryDirectory() as tmp:
        def write(path, obj):
            common.save_json(Path(tmp) / path.name, obj)

        with (patch.object(module, "_is_unseen", timed),
              patch.object(module, "_load_seen", history),
              patch.object(module, "_group", timed_group),
              patch.object(module, "now_utc", lambda: now),
              patch.object(news_search, "now_utc", lambda: now),
              patch.object(module, "save_json", write),
              patch.object(news_retry, "save_json", write),
              redirect_stdout(StringIO()) as log):
            start = perf_counter()
            module.main()
            elapsed = perf_counter() - start
        outputs = [(Path(tmp) / name).read_bytes()
                   for name in ("pending.json", "news-retry.json")]
    return (seconds, group_seconds, elapsed), (decisions, log.getvalue(), outputs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--history-factor", type=int, default=1)
    args = parser.parse_args()
    if args.rounds < 1 or args.history_factor < 1:
        parser.error("--rounds and --history-factor must be positive")
    spec = spec_from_file_location("before", args.baseline)
    before = module_from_spec(spec)
    spec.loader.exec_module(before)
    now = common.parse_iso(common.load_json(common.DATA_DIR / "pending.json", {})["generatedUtc"])
    print("snapshot:", now, "recent titles:", len(dedupe._load_seen(now)[1]) * args.history_factor)
    versions = [before, dedupe]
    results = {module: [] for module in versions}
    reference = None
    for _ in range(args.rounds):
        for module in versions:
            timings, output = replay(module, now, args.history_factor)
            if reference is None:
                reference = output
                print(output[1], "novelty checks:", len(output[0]))
            elif output != reference:
                raise AssertionError("novelty decisions, log, pending or retry output differs")
            results[module].append(timings)
            print(module.__name__, timings, flush=True)
        versions.reverse()
    for i, label in enumerate(("_is_unseen", "_group", "main")):
        old, new = [median(t[i] for t in rows) for rows in results.values()]
        print(f"{label}: {old:.4f}s -> {new:.4f}s ({old/new:.2f}x)" if new else f"{label}: no work")


if __name__ == "__main__":
    main()
