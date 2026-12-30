"""Persistent story retry budgets without API calls or production writes."""
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import news_retry


def story(n, extra=False):
    urls = [f"https://example.com/news/{n}"]
    if extra:
        urls.append(f"https://official.example.com/news/{n}")
    return {"id": str(n), "items": [{"url": u, "title": "Test news"} for u in urls]}


def main():
    now = datetime(2026, 10, 1, tzinfo=timezone.utc)
    with tempfile.TemporaryDirectory() as tmp, patch.object(news_retry, "DATA_DIR", Path(tmp)):
        ledger = news_retry.RetryLedger(now)
        # Overlapping rows must retain the oldest tie and track new aliases
        # even when all source URLs were known before the group was joined.
        a, b = story(200), story(201)
        joined = {"items": a["items"] + b["items"]}
        ledger.failure(a, content=True)
        ledger.failure(b, content=True)
        first_key = ledger.state(a)[0]
        assert ledger.state(joined)[0] == first_key
        ledger.failure(joined, content=True)
        assert ledger.state(b)[0] == first_key
        ledger.save()
        ledger = news_retry.RetryLedger(now)
        assert ledger.state(b)[0] == first_key
        ledger.complete(b)
        assert not ledger.rows and ledger.state(a) == (None, None)
        group = story(1)
        group["items"][0]["fulltext"] = "private text"
        ledger.hold_for_editor(group, "issues", existing=True)
        ledger.save()
        held = news_retry.RetryLedger(now).state(group)[1]
        assert held["editorialHold"] == {
            "groupId": "1", "groupKind": "event", "revision": True, "reason": "issues"}
        assert "private text" not in ledger.path.read_text(encoding="utf-8")
        ledger.insufficient(group)
        assert "editorialHold" not in ledger.state(group)[1]
        ledger.complete(group)
        ledger.hold_for_editor(group, "unavailable")
        assert ledger.state(group)[1]["editorialHold"]["reason"] == "unavailable"
        ledger.save()
        assert "private text" not in ledger.path.read_text(encoding="utf-8")
        assert not ledger.plan([group], 10)[0]
        ledger = news_retry.RetryLedger(now + timedelta(hours=1))
        assert ledger.plan([group], 10)[0] == [group]
        assert ledger.state(group)[1]["contentFailures"] == 0
        ledger = news_retry.RetryLedger(now)
        ledger.complete(group)
        for failure, hours in enumerate((2, 6, 24), 1):
            ledger.failure(group, content=True)
            ledger.save()
            ledger = news_retry.RetryLedger(now)
            assert ledger.state(group)[1]["contentFailures"] == failure
            chosen, deferred = ledger.plan([group | {"id": "regenerated"}], 10)
            assert not chosen and len(deferred) == 1
            now += timedelta(hours=hours)
            ledger = news_retry.RetryLedger(now)
            assert ledger.plan([group], 10)[0] == [group]
        ledger.failure(group, content=True)
        ledger.save()
        ledger = news_retry.RetryLedger(now + timedelta(days=1))
        assert ledger.exhausted(group)
        assert not ledger.plan([group], 10)[0]
        renewed = story(1, extra=True)
        assert ledger.plan([renewed], 10)[0] == [renewed]
        assert ledger.state(renewed)[1]["contentFailures"] == 0
        assert not ledger.exhausted(group)
        ledger.failure(renewed, content=True)
        ledger.complete(renewed)
        assert not ledger.rows

        trials = [story(n) for n in range(30, 35)]
        for group, key in zip(trials, ("a", "a", "b", "c", "d")):
            group["items"][0]["sourceKey"] = key
            ledger.insufficient(group)
        ledger.now += timedelta(hours=6)
        ledger.insufficient(trials[3])
        ledger.insufficient(trials[4])
        chosen, deferred = ledger.plan([trials[3], *trials[:3]], 12)
        assert chosen == [trials[0], trials[2]] and deferred == [trials[1], trials[3]]
        ledger.now += timedelta(hours=6)
        assert ledger.plan(list(reversed(trials)), 12)[0] == [trials[2], trials[1]]
        trials[3]["items"][0]["summary"] = "The carrier updated the schedule for the summer season."
        assert news_retry.news_policy(trials[3]).priority == "standard"
        assert ledger.plan(trials, 12)[0][0] is trials[3]
        trials[3]["items"][0].pop("summary")
        trials[-1]["items"][0]["title"] = "SyberJet unveils aircraft mockup"
        assert len(ledger.plan(trials, 12)[0]) == 2
        trials[3]["items"][0]["title"] = "SyberJet aircraft crash"
        assert ledger.plan(trials, 12)[0][0] is trials[3]
        for g in trials:
            ledger.complete(g)
        now = ledger.now

        for n in range(5):
            ledger.failure(story(n), content=False)
        ledger.now += timedelta(hours=2)
        fresh = [story(n) for n in range(10, 22)]
        chosen, deferred = ledger.plan([story(n) for n in range(5)] + fresh, 10)
        assert chosen[:8] == fresh[:8]
        assert len(chosen) == 10 and len(deferred) == 7
        assert all(r["contentFailures"] == 0 for r in ledger.rows.values())
        for _ in range(5):
            ledger.failure(story(0), content=False)
        assert not ledger.exhausted(story(0))
        assert ledger.state(story(0))[1]["nextRetryUtc"] == news_retry.iso_minute(
            ledger.now + timedelta(hours=24))
        ledger.save()
        assert not news_retry.RetryLedger(ledger.now + timedelta(days=31)).rows
    print("PASS retry persistence, 2/6/24h backoff, cap, new sources and provider separation")


if __name__ == "__main__":
    main()
