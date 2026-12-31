"""Offline first-edition replay. An alert or a later edit is not a factual error.

Run from a clean checkout with main history. Uses only Git blobs and local rules.
No provider requests, changes to data/, or verbatim evidence in the report.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import timedelta
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
from common import parse_iso
from admin_page import override_path
from scheduled_news import copy_problem
import write


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def editions(ref, start):
    # First-parent order reflects what entered main, including squashed PRs.
    changes = git("log", "--first-parent", "--reverse", "--no-abbrev", "--raw",
                  "--format=", "--since=" + start.isoformat(), ref, "--", "data/articles")
    blobs = dict.fromkeys(line.split()[3] for line in changes.splitlines()
                          if line.startswith(b":") and line.split()[4] != b"D")
    earliest = {}
    with subprocess.Popen(["git", "cat-file", "--batch"], cwd=ROOT,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        for blob in blobs:
            proc.stdin.write(blob + b"\n")
            proc.stdin.flush()
            size = int(proc.stdout.readline().split()[2])
            data = json.loads(proc.stdout.read(size))
            if proc.stdout.read(1) != b"\n":
                raise RuntimeError("Truncated Git object")
            for row in data["articles"]:
                earliest.setdefault(row["id"], row)
        proc.stdin.close()
        if proc.wait():
            raise RuntimeError("Git history incomplete")
    return earliest


def check(row):
    facts = row.get("facts") or (row.get("scheduledNews") or {}).get("facts", [])
    urls = [s["url"] for s in row["sources"] if not s["name"].startswith("Archive:")]
    return copy_problem(row, facts, urls)


def describe_edits(row, reviewed, counts):
    """Overlapping diagnostics, not judgements on the truth of either version."""
    counts["total"] += 1
    if reviewed.get("redirectToArticleId"):
        counts["redirect"] += 1
        return
    if not any(row.get(lang) != reviewed.get(lang) for lang in ("zh", "en")):
        counts["unchangedCopy"] += 1
        return
    for field in ("title", "summary", "body"):
        counts[field] += any(row[lang].get(field) != reviewed[lang].get(field)
                             for lang in ("zh", "en"))
    def numbers(edition):
        return [sorted(re.findall(r"\d+(?:\.\d+)?",
                                  " ".join(edition[lang].get(key, "") for key in ("title", "summary"))))
                for lang in ("zh", "en")]
    def urls(edition):
        return {s["url"] for s in edition.get("sources", [])}
    counts["differentLeadNumerals"] += numbers(row) != numbers(reviewed)
    counts["differentSourceUrls"] += urls(row) != urls(reviewed)
    facts = row.get("facts") or (row.get("scheduledNews") or {}).get("facts", [])
    counts["noVerbatimQuote"] += not any(f.get("sourceQuote") for f in facts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", default="HEAD")
    parser.add_argument("--end", required=True, help="exclusive UTC timestamp")
    parser.add_argument("--days", type=int, default=7)
    args = parser.parse_args()
    ref = git("rev-parse", "--verify", "--end-of-options", args.ref + "^{commit}").decode().strip()
    end = parse_iso(args.end)
    start = end - timedelta(days=args.days)
    # Include preceding editions as event candidates. Never use future edits
    # or redirects as evidence for the original publication decision.
    originals = editions(ref, start - timedelta(days=32))
    review_paths = set(git("ls-tree", "-r", "--name-only", ref, "data/editorial-overrides")
                       .decode().splitlines())
    stats, reasons, edits = Counter(), Counter(), Counter()
    recent, delay = [], []
    for row in sorted(originals.values(), key=lambda r: parse_iso(r["publishedUtc"])):
        published = parse_iso(row["publishedUtc"])
        if published >= end:
            break
        if published < start:
            recent.append(row)
            continue
        article_id = row["id"]
        path = "data/" + override_path(article_id)
        override = path in review_paths
        reviewed = json.loads(git("show", ref + ":" + path)) if override else row
        stats["firstEditions"] += 1
        stats["overrides"] += override
        stats["overrideRedirects"] += bool(reviewed.get("redirectToArticleId") and override)
        stats["copyChanged"] += any(reviewed.get(k) != row.get(k) for k in ("zh", "en"))
        reason = check(row)
        if reason:
            reasons[reason] += 1
            stats["copyFlags"] += 1
            stats["flagsWithOverride"] += override
        elif override:
            describe_edits(row, reviewed, edits)
        if override and not reviewed.get("archived"):
            stats["liveOverrideFlags"] += bool(check(reviewed))
        if row.get("sourcePublishedUtc") and not row.get("sourceDateOnly"):
            minutes = (published - parse_iso(row["sourcePublishedUtc"])).total_seconds() / 60
            if minutes >= 0:
                delay.append(minutes)
        # A separate proxy: use bilingual first-edition leads, NOT unavailable
        # historical source pages. Do not combine with the copy alerts.
        recent = [a for a in recent if published - parse_iso(a["publishedUtc"]) <= timedelta(days=31)]
        if row.get("articleFormat") != "roundup":
            item = {field: " ".join(row[lang].get(field, "") for lang in ("zh", "en"))
                    for field in ("title", "summary")}
            item["fulltext"] = " ".join(row["en"].get("body", [])[:3])
            records = [{"article": a} for a in recent]
            if hasattr(write, "_overlap"):
                match = write._overlap({"items": [item]}, records, recent, [], {}, published)
                target = match[1] if match else None
            else:
                target = write._directive_overlap(" ".join(item.values()), records, [], published)
            if target:
                stats["eventProxies"] += 1
                stats["matchingOverrideTargets"] += target == reviewed.get("redirectToArticleId")
        recent.append(row)
    print(json.dumps(dict(ref=ref, start=start.isoformat(), end=end.isoformat(),
                          counts=stats, reasons=reasons, unflaggedEdits=edits,
                          delaySamples=len(delay),
                          meanSourceLagMinutes=round(sum(delay)/len(delay), 1) if delay else None),
                     indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
