"""Offline regression checks for weekly serious-incident navigation."""
from __future__ import annotations

from datetime import timedelta
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))

import build  # noqa: E402
from site_snapshot import ensure_site


def main() -> None:
    ensure_site(build)

    stats = json.loads(
        (ROOT / "data" / "stats.json").read_text(encoding="utf-8"))
    # An editorial redirect can be newer than stats.json. Count distinct
    # linked occurrences from the ledger, independent of the template.
    cutoff = build.parse_iso(stats["updatedUtc"]) - timedelta(days=7)
    raw = json.loads((ROOT / "data/incidents.json").read_text(encoding="utf-8"))
    expected = set()
    for row in raw:
        article_id = row["articleId"]
        folder = ROOT / "site" / "news" / build.public_article_id(article_id)
        if row.get("sev") not in {"acc", "ser"} or build.parse_iso(row["date"]) < cutoff:
            continue
        redirect = re.search(r'content="0;url=/news/([^/]+)/"',
                             (folder / "index.html").read_text(encoding="utf-8"))
        expected.add((redirect[1] if redirect else article_id, row["date"]))
    home = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    en_home = (ROOT / "site" / "en" / "index.html").read_text(encoding="utf-8")
    incidents = (ROOT / "site" / "incidents" / "index.html").read_text(encoding="utf-8")
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")

    assert 'href="/incidents/?filter=week"' in home
    assert 'href="/en/incidents/?filter=week"' in en_home
    assert 'data-filter-sev="week"' in incidents
    weekly_rows = re.findall(
        r'<article data-sev="(?:acc|ser)" data-weekly-serious="true"[^>]*>.*?</article>',
        incidents,
        re.DOTALL,
    )
    assert len(weekly_rows) == len(expected)
    for page in (home, en_home):
        tile = re.search(r'href="[^"]*/incidents/\?filter=week"[^>]*>\s*'
                         r'<div class="stat-value">(\d+)</div>', page)
        assert tile and int(tile[1]) == len(expected)
    assert all(
        'class="incident-article-link"' in row for row in weekly_rows)
    assert all('class="incident-date-link"' in row for row in weekly_rows)
    assert 'new URLSearchParams(window.location.search)' in script
    assert 'row.dataset.weeklySerious === "true"' in script

    print("test_incident_navigation: OK")


if __name__ == "__main__":
    main()
